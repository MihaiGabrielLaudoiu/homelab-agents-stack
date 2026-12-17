from __future__ import annotations

import pathlib

from agentcore import statements

UPLOADS = pathlib.Path("/uploads")


def _first(*names: str) -> pathlib.Path | None:
    for name in names:
        path = UPLOADS / name
        if path.exists():
            return path
    return None


class TestUnicodeAmounts:
    def test_typographic_minus_is_negative(self):
        assert statements._parse_amount("−0,45") == -0.45
        assert statements._numeric_cell("−0,45") == -0.45

    def test_thousands_separator(self):
        assert statements._numeric_cell("1.043,06") == 1043.06

    def test_spreadsheet_float(self):
        assert statements._numeric_cell(12.5) == 12.5


class TestColumnMapping:
    def test_concept_does_not_hijack_amount(self):
        header = ["Fecha operación", "Fecha valor", "Concepto", "Importe", "Saldo", "Divisa"]
        assert statements._find_column(header, "importe", "amount") == 3
        assert statements._find_column(header, "saldo", "balance") == 4
        assert statements._find_column(header, "fecha operacion", "fecha") == 0
        assert statements._find_column(header, "concepto") == 2

    def test_grid_parses_real_rows(self):
        rows = [
            ["", "", "CUENTA SANTANDER", "FECHA"],
            ["Movimientos"],
            ["Fecha operación", "Fecha valor", "Concepto", "Importe", "Saldo", "Divisa"],
            ["19/10/2026", "17/10/2026", "COMPRA NORDISVEN", "−0,45", "4,09", "EUR"],
            ["15/10/2026", "15/10/2026", "TRANSFERENCIA DE TITULAR", "59,00", "64,15", "EUR"],
        ]
        movements = statements.parse_delimited_grid(rows, "Santander")
        assert len(movements) == 2
        expense, income = movements
        assert expense.kind == "expense" and expense.amount == 0.45
        assert expense.date == "2026-10-19" and expense.balance == 4.09
        assert income.kind == "income" and income.amount == 59.0


class TestBankTextLayout:
    def test_parses_spanish_text_export(self):
        text = (
            "Saldo disponible 4,09€ (a fecha 20 oct 2026)\n"
            "19 oct 2026   Compra Nordisven   −0,45€   4,09€\n"
            "F. valor: 17 oct 2026\n"
            "15 oct 2026   Transferencia De Titular   59,00€   64,15€\n"
        )
        movements = statements.parse_bank_text_layout(text, "Santander")
        assert len(movements) == 2
        assert movements[0].kind == "expense" and movements[0].date == "2026-10-19"
        assert movements[1].kind == "income" and movements[1].balance == 64.15
        assert "17 oct" not in movements[0].description


class TestRealExports:
    def test_xlsx_and_csv_agree(self):
        xlsx = _first("1792503335-export_excel.xlsx")
        csv_file = _first("1792512681-export_excel-2_2.csv", "1792508825-export_excel-2_2.csv")
        if not xlsx or not csv_file:
            import pytest

            pytest.skip("exportes reales no disponibles en /uploads")
        a = statements.parse_file(xlsx, "Santander")
        b = statements.parse_file(csv_file, "Santander")
        assert a["count"] > 1500 and b["count"] > 1500
        assert abs(a["total_expense"] - b["total_expense"]) < 0.01
        # The export is newest-first: first row = today, last row = oldest.
        assert a["current_balance"] == 4.09
        assert a["initial_balance"] > 1000

    def test_revolut_export_still_works(self):
        path = _first("recibido-1792493398.csv")
        if not path:
            import pytest

            pytest.skip("export de Revolut no disponible")
        result = statements.parse_file(path, "Revolut")
        assert result["count"] > 100
        assert result["kinds"]["expense"] > 20
