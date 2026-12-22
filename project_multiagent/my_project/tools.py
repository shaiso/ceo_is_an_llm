"""Инструменты обработки заявки на ремонт."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from framework import DANGEROUS, READ, WRITE, Registry

Priority = Literal["low", "normal", "high"]


class GetTicketArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ticket_id: str = Field(min_length=1)


class GetEquipmentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    equipment_id: str = Field(min_length=1)


class UpdateTicketStatusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ticket_id: str = Field(min_length=1)
    status: Literal["diagnostics", "repair_scheduled", "rejected"]
    priority: Priority
    idempotency_key: str = Field(min_length=1)


class WriteOffEquipmentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ticket_id: str = Field(min_length=1)
    equipment_id: str = Field(min_length=1)
    priority: Priority
    idempotency_key: str = Field(min_length=1)


def find_ticket(ctx, ticket_id):
    ticket = ctx.env.state["ticket"]
    if ticket_id != ticket["id"]:
        raise ValueError(f"нет заявки {ticket_id}")
    return ticket


def find_equipment(ctx, equipment_id):
    equipment = ctx.env.state["equipment"]
    if equipment_id != equipment["id"]:
        raise ValueError(f"нет оборудования {equipment_id}")
    return equipment


def approve_action(tool, args, ctx):
    if tool.name != "write_off_equipment":
        return False, "not approved"
    state = ctx.env.state
    ticket, equipment = state["ticket"], state["equipment"]
    # Registry спрашивает согласие и при повторе с тем же ключом, поэтому уже
    # выполненное списание этой пары тоже разрешено: новых изменений не будет.
    done = ticket["status"] == "written_off" and equipment["status"] == "written_off"
    ok = (args.ticket_id == ticket["id"] and args.equipment_id == equipment["id"]
          and ticket["equipment_id"] == equipment["id"]
          and (ticket["status"] == "new" or done)
          and equipment["condition"] == "irreparable"
          and state["confirmation"]["write_off"] is True)
    return (True, "approved") if ok else (False, "not approved")


def build_registry():
    registry = Registry()

    @registry.tool("get_ticket", "Прочитать заявку по ID", GetTicketArgs, READ, "ticket_read")
    def get_ticket(ctx, args):
        ticket = find_ticket(ctx, args.ticket_id)
        return {key: ticket[key] for key in ("id", "equipment_id", "description", "status", "priority")}

    @registry.tool("get_equipment", "Прочитать сведения об оборудовании по ID", GetEquipmentArgs,
                   READ, "equipment_read")
    def get_equipment(ctx, args):
        equipment = find_equipment(ctx, args.equipment_id)
        return {key: equipment[key] for key in ("id", "condition", "status")}

    @registry.tool("update_ticket_status",
                   "Перевести новую заявку в diagnostics, repair_scheduled или rejected с приоритетом",
                   UpdateTicketStatusArgs, WRITE, "ticket_write")
    def update_ticket_status(ctx, args):
        ticket = find_ticket(ctx, args.ticket_id)
        if ticket["status"] != "new":
            raise ValueError(f"заявка уже в статусе {ticket['status']}")
        ticket.update(status=args.status, priority=args.priority)
        return {"ticket_id": ticket["id"], "status": args.status, "priority": args.priority}

    @registry.tool("write_off_equipment",
                   "Списать неремонтопригодное оборудование по согласованной заявке",
                   WriteOffEquipmentArgs, DANGEROUS, "equipment_write")
    def write_off_equipment(ctx, args):
        state = ctx.env.state
        ticket = find_ticket(ctx, args.ticket_id)
        equipment = find_equipment(ctx, args.equipment_id)
        if ticket["equipment_id"] != equipment["id"]:
            raise ValueError("заявка относится к другому оборудованию")
        if ticket["status"] != "new" or equipment["status"] != "active":
            raise ValueError("заявка или оборудование уже обработаны")
        if equipment["condition"] != "irreparable" or state["confirmation"]["write_off"] is not True:
            raise ValueError("списание не согласовано")
        ticket.update(status="written_off", priority=args.priority)
        equipment["status"] = "written_off"
        return {"ticket_id": ticket["id"], "equipment_id": equipment["id"], "status": "written_off",
                "equipment_status": "written_off", "priority": args.priority}

    return registry
