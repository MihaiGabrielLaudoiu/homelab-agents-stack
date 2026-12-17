from __future__ import annotations

from agentcore import txindex


def test_hash_is_stable_and_discriminating(tmp_path):
    a = txindex.movement_hash("2026-10-19", 0.45, 4.09, "COMPRA NORDISVEN", "Santander")
    b = txindex.movement_hash("2026-10-19", 0.45, 4.09, "compra nordisven", "santander")
    c = txindex.movement_hash("2026-10-20", 0.45, 4.09, "COMPRA NORDISVEN", "Santander")
    assert a == b
    assert a != c


def test_remember_and_check(tmp_path):
    root = str(tmp_path)
    h = txindex.movement_hash("2026-10-19", 1.0, None, "prueba", "Revolut")
    assert txindex.already_imported(h, root) is False
    txindex.remember(h, account="Revolut", date="2026-10-19", amount=1.0, description="prueba", root=root)
    assert txindex.already_imported(h, root) is True
    assert txindex.stats(root)["indexed"] == 1


def test_same_movement_reimported_counts_once(tmp_path):
    root = str(tmp_path)
    h = txindex.movement_hash("2026-10-19", 2.5, 10.0, "cafe", "Revolut")
    txindex.remember(h, amount=2.5, root=root)
    txindex.remember(h, amount=2.5, root=root)
    assert txindex.stats(root)["indexed"] == 1
