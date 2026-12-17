from __future__ import annotations

import pytest

from agentcore import docstore, facts


@pytest.fixture()
def memdir(tmp_path):
    return str(tmp_path)


class TestPermanentFacts:
    def test_remember_and_load(self, memdir):
        result = facts.remember("Finanzas", "Cuenta principal es Santander", root=memdir)
        assert result["saved"] is True
        content = facts.load(memdir)
        assert "Santander" in content
        assert "## Finanzas" in content

    def test_duplicate_is_not_stored_twice(self, memdir):
        facts.remember("Proyectos", "Finca en Oregón", root=memdir)
        second = facts.remember("Proyectos", "Finca en Oregón", root=memdir)
        assert second["saved"] is False
        assert facts.load(memdir).count("Finca en Oregón") == 1

    def test_forget_removes_it(self, memdir):
        facts.remember("Usuario y preferencias", "Prefiere respuestas breves", root=memdir)
        removed = facts.forget("respuestas breves", root=memdir)
        assert removed["removed"] == 1
        assert "respuestas breves" not in facts.load(memdir)

    def test_render_for_prompt(self, memdir):
        facts.remember("Infraestructura", "Servidor en 192.168.1.100", root=memdir)
        block = facts.render_for_prompt(memdir)
        assert "Hechos permanentes" in block and "192.168.1.100" in block

    def test_render_empty_when_no_facts(self, memdir):
        assert facts.render_for_prompt(memdir) == ""


class TestDocStore:
    def test_ingest_search_and_read(self, memdir, tmp_path):
        note = tmp_path / "apuntes.txt"
        note.write_text(
            "Capítulo 1: escaneo de puertos con nmap.\n"
            + "relleno " * 500
            + "\nCapítulo 2: análisis de tráfico con tcpdump y filtros BPF.\n",
            encoding="utf-8",
        )
        result = docstore.ingest(note, root=memdir)
        assert result["ingested"] is True
        hits = docstore.search("tcpdump", root=memdir)
        assert hits and hits[0]["filename"] == "apuntes.txt"
        pages = docstore.read_pages("apuntes.txt", 1, 5, root=memdir)
        assert "página 1" in pages["text"]

    def test_ingest_is_idempotent(self, memdir, tmp_path):
        note = tmp_path / "doc.md"
        note.write_text("contenido estable", encoding="utf-8")
        first = docstore.ingest(note, root=memdir)
        second = docstore.ingest(note, root=memdir)
        assert first["ingested"] is True
        assert second.get("already_indexed") is True

    def test_unknown_extension_rejected(self, memdir, tmp_path):
        binary = tmp_path / "imagen.bin"
        binary.write_bytes(b"\x00\x01")
        assert docstore.ingest(binary, root=memdir)["ingested"] is False

    def test_read_pages_caps_at_five(self, memdir, tmp_path):
        note = tmp_path / "largo.txt"
        note.write_text("palabra " * 8000, encoding="utf-8")
        docstore.ingest(note, root=memdir)
        result = docstore.read_pages("largo.txt", 1, 50, root=memdir)
        assert result["end"] - result["start"] <= 4
