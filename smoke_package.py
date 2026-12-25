"""Run the extracted release using the exact command in its MCP manifest."""
import asyncio
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from pypdf import PdfReader


async def main(state):
    root = Path(sys.argv[1]).resolve()
    config = json.loads((root / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["saby-presto"]
    args = [arg.replace("${PLUGIN_ROOT}", str(root)) for arg in config["args"]]
    env = {key: value for key, value in os.environ.items() if not key.startswith("SABY_")}
    env.update(SABY_STATE_DIR=state, SABY_ENABLE_WRITES="0")
    params = StdioServerParameters(command=config["command"], args=args, cwd=root, env=env)
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        listing = await session.list_tools()
        readonly = {tool.name for tool in listing.tools if tool.annotations and tool.annotations.read_only_hint}
        assert {"list_stock_companies", "list_stock_warehouses", "get_live_stock_balances",
                "get_bank_statement_totals"}.issubset(readonly)
        assert (await session.call_tool("get_bank_statement_totals", {"as_of": "2026-02-30"})).is_error
        assert (await session.call_tool("get_live_stock_balances", {"company_id": 1, "warehouse_id": 1})).is_error
        assert {"get_attention_summary", "search_incoming_documents"}.issubset({tool.name for tool in listing.tools})
        for tool in ("get_attention_summary", "search_incoming_documents"):
            assert (await session.call_tool(tool, {"inn": "invalid"})).is_error
        assert {"check_plugin_updates", "confirm_installation"}.issubset({tool.name for tool in listing.tools})
        update = await session.call_tool("check_plugin_updates", {"refresh": False})
        assert not update.is_error
        installed = json.loads((root / "plugin.json").read_bytes())["version"]
        assert json.loads(update.content[0].text)["installed"] == installed
        assert {"list_ofd_cash_registers", "get_cash_shifts", "list_accounting_documents", "read_accounting_document",
                "list_organizations", "list_reporting_events", "list_warehouses", "get_warehouse", "get_crm_lead_status",
                "list_employees", "list_departments", "list_catalog", "list_service_staff", "get_service_availability",
                "prepare_monthly_backup", "confirm_monthly_backup", "get_backup_status", "disable_monthly_backup",
                    "get_regulator_notice", "get_regulator_file", "list_regulator_notices", "get_bank_statement", "reconcile_bank_payments", "get_edo_file", "list_stock_documents",
                    "get_stock_balances", "get_staff_leave", "find_crm_leads", "list_sent_documents", "list_counterparty_responses", "list_incoming_documents", "get_bank_balances", "get_report_calendar", "get_notifications"}.issubset({tool.name for tool in listing.tools})
        assert {"setup_counterparty_lookup", "search_counterparty", "search_local_documents",
                "get_accounting_shift_payments", "read_trade_attachment", "print_invoice", "print_upd",
                "print_m2"}.issubset({tool.name for tool in listing.tools})
        result = await session.call_tool("setup_counterparty_lookup", {})
        assert not result.is_error
        company = {"name": "Учебная организация", "inn": "0000000000", "address": "Учебный город"}
        bank = {"name": "Учебный банк", "account": "0" * 20}
        trade = {"date": "2026-12-14", "number": "17", "seller": dict(company, name="Поставщик бумаги"),
                 "buyer": company, "prices_include_vat": True, "basis": "Договор № 1",
                 "items": [{"name": "Бумага", "quantity": 10, "unit": "пач.", "vat": "none", "price": 100}]}

        async def print_pdf(tool, fields):
            response = await session.call_tool(tool, fields)
            assert not response.is_error, response.content[0].text
            resource = response.content[1].resource
            assert resource.mime_type == "application/pdf"
            return resource.blob, PdfReader(BytesIO(base64.b64decode(resource.blob))).pages

        blob, _ = await print_pdf("print_invoice", dict(trade, bank=dict(bank, bik="0" * 9, corr_account="0" * 20)))
        result = await session.call_tool("read_trade_attachment", {"format": "pdf", "content_base64": blob})
        assert not result.is_error, result.content[0].text
        order = json.loads(result.content[0].text)
        assert order["needs_review"] and order["items"][0]["quantity"] == "10"
        _, pages = await print_pdf("print_m2", {
            "number": "7", "date": trade["date"], "valid_until": "2026-12-20", "organization": company,
            "okpo": "0" * 8, "supplier": {"name": order["seller"]["name"]}, "basis": order["basis"],
            "items": order["items"], "bank": bank,
            "representative": {"name": "Тестов Тест Тестович", "position": "Экспедитор", "fill_passport_by_hand": True},
        })
        assert len(pages) == 2 and "Десять" in pages[1].extract_text()
        _, pages = await print_pdf("print_upd", trade)
        assert "Статус 2" in pages[0].extract_text()
        result = await session.call_tool("get_item", {"externalId": "invalid"})
        assert result.is_error
        result = await session.call_tool("get_cash_shifts", {"inn": "1234567890", "dateFrom": "2026-12-03T00:00:00", "dateTo": "2026-12-04T00:00:00", "startId": 5})
        assert result.is_error
        print("Архив: команда манифеста запущена, MCP обмен работает, ошибочный ввод отклонён.")


if __name__ == "__main__":
    with TemporaryDirectory() as state:
        asyncio.run(main(state))
