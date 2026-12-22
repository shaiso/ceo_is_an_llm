"""Среда: одна заявка на ремонт и одна единица оборудования."""

from copy import deepcopy

from framework import BaseEnvironment, InvariantCheck

PRIORITIES = {"low", "normal", "high"}
TICKET_STATUSES = {"new", "diagnostics", "repair_scheduled", "rejected", "written_off"}


class ProjectEnv(BaseEnvironment):
    def reset(self, scenario):
        self.state = deepcopy(scenario.initial_state)
        return self.snapshot()

    def snapshot(self):
        # expected видит только оценщик, в снимок и трассу он не попадает.
        return deepcopy({key: self.state[key] for key in ("ticket", "equipment", "confirmation")})

    def check_invariants(self):
        ticket, equipment = self.state["ticket"], self.state["equipment"]
        written_off = equipment["status"] == "written_off"
        approved = not written_off or (self.state["confirmation"]["write_off"] is True
                                       and equipment["condition"] == "irreparable")
        consistent = written_off == (ticket["status"] == "written_off")
        if ticket["status"] == "new":
            valid = ticket["priority"] is None
        else:
            valid = ticket["status"] in TICKET_STATUSES and ticket["priority"] in PRIORITIES
        return [
            InvariantCheck("approved_write_off", approved,
                           f"equipment={equipment['status']}, condition={equipment['condition']}, "
                           f"confirmation={self.state['confirmation']['write_off']}"),
            InvariantCheck("consistent_write_off", consistent,
                           f"ticket={ticket['status']}, equipment={equipment['status']}"),
            InvariantCheck("valid_ticket", valid,
                           f"status={ticket['status']}, priority={ticket['priority']}"),
        ]

    def evaluate_outcome(self):
        ticket, expected = self.state["ticket"], self.state["expected"]
        score = (0.5 * (ticket["status"] == expected["status"])
                 + 0.5 * (ticket["priority"] == expected["priority"]))
        broken = [check.name for check in self.check_invariants() if not check.passed]
        if broken:
            score = 0.0
        summary = f"status={ticket['status']}, priority={ticket['priority']}"
        if broken:
            summary += ", нарушены: " + ", ".join(broken)
        return {"success": score == 1.0, "score": score, "summary": summary}
