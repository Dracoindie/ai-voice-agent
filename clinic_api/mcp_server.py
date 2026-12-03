"""Model Context Protocol server for the clinic.

Mounted on the API at /mcp (streamable HTTP). The voice agent loads these tools
through LiveKit's MCPToolset, and any other MCP client (Claude Desktop, an IDE,
another agent) can use them too. Only read-only tools are exposed here; changes
to bookings stay on the authenticated REST endpoints with identity checks.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from shared.kb import get_kb

from .service import ClinicError, ClinicService


def build_mcp(get_service, on_gap=None) -> MCPServer:
    """on_gap(query, best_score) is called when the knowledge base has no answer, so
    MCP clients feed the self-improving loop too."""
    mcp = MCPServer(
        "clinic",
        instructions="Read-only tools for Sunrise Clinic: approved knowledge base, doctors and free slots.",
        version="1.0.0",
    )

    @mcp.tool()
    def search_knowledge_base(query: str) -> dict[str, Any]:
        """Search the clinic's approved knowledge base (hours, fees, policies, services, doctors).

        Returns matching passages. If found is false, the knowledge base does not cover the
        question: say you don't have that information and offer to connect the caller to staff.
        """
        res = get_kb().answer(query)
        if not res["found"] and on_gap is not None:
            try:
                on_gap(query, res["best_score"])
            except Exception:  # never fail the tool over logging
                pass
        return {
            "found": res["found"],
            "passages": [{"title": r["title"], "text": r["text"], "source": r["source"]} for r in res["results"]],
            "best_score": res["best_score"],
        }

    @mcp.tool()
    def get_doctor(name_or_specialty: str) -> dict[str, Any]:
        """Doctor profile(s) by name, specialty or symptom: specialty, fee, languages and weekly hours."""
        service: ClinicService = get_service()
        doctors = service.match_doctors(name_or_specialty)
        return {
            "doctors": [
                {k: d[k] for k in ("id", "name", "specialty", "qualifications", "languages", "fee_inr", "schedule")}
                for d in doctors[:5]
            ]
        }

    @mcp.tool()
    def get_free_slots(doctor_or_specialty: str = "", date: str = "", time_of_day: str = "") -> dict[str, Any]:
        """Free appointment slots for a doctor or specialty from a date (YYYY-MM-DD, default today)."""
        service: ClinicService = get_service()
        try:
            return service.availability(doctor_or_specialty or None, date or None, time_of_day or None)
        except ClinicError as e:
            return e.to_dict()

    return mcp
