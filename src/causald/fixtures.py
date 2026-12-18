"""Built-in zero-download DuckDB fixtures (tpch and retail_traps)."""

from __future__ import annotations

import duckdb


def load_tpch(conn: duckdb.DuckDBPyConnection, sf: float = 0.01) -> None:
    """Load DuckDB's built-in TPC-H dataset into the connection."""
    conn.execute("INSTALL tpch; LOAD tpch;")
    conn.execute(f"CALL dbgen(sf={sf});")


def load_retail_traps(conn: duckdb.DuckDBPyConnection) -> None:
    """Create a synthetic 5-table retail/POS schema with realistic production traps."""
    conn.execute(
        """
        CREATE TABLE stores (
            store_id INTEGER PRIMARY KEY,
            store_name VARCHAR,
            region VARCHAR,
            is_test_store BOOLEAN DEFAULT FALSE
        );
        INSERT INTO stores VALUES
            (1, 'Downtown Flagship', 'East', FALSE),
            (2, 'Westside Mall', 'West', FALSE),
            (3, 'Airport Kiosk', 'East', FALSE),
            (999, 'QA Sandbox Store', 'Internal', TRUE);

        CREATE TABLE products (
            sku_id INTEGER PRIMARY KEY,
            product_name VARCHAR,
            category VARCHAR,
            unit_cost DOUBLE
        );
        INSERT INTO products VALUES
            (101, 'Espresso Machine', 'Appliances', 120.0),
            (102, 'Pour Over Kettle', 'Appliances', 35.0),
            (103, 'Single Origin Beans', 'Consumables', 8.0),
            (104, 'Ceramic Mug', 'Accessories', 4.5);

        CREATE TABLE ord_hdr_t (
            ord_id INTEGER PRIMARY KEY,
            store_id INTEGER,
            ord_ts TIMESTAMP,
            status_cd VARCHAR,
            is_deleted INTEGER DEFAULT 0
        );
        INSERT INTO ord_hdr_t VALUES
            (1001, 1, '2026-07-05 10:15:00', 'COMPLETE', 0),
            (1002, 1, '2026-07-12 14:30:00', 'VOID', 0),
            (1003, 2, '2026-07-18 09:00:00', 'COMPLETE', 0),
            (1004, 3, '2026-08-02 16:45:00', 'COMPLETE', 1),
            (1005, 999, '2026-08-10 11:00:00', 'COMPLETE', 0),
            (1006, 2, '2026-08-15 18:20:00', 'COMPLETE', 0);

        CREATE TABLE ord_line_t (
            line_id INTEGER PRIMARY KEY,
            ord_id INTEGER,
            sku_id INTEGER,
            qty INTEGER,
            amt_net_lc DOUBLE,
            amt_tax_lc DOUBLE
        );
        INSERT INTO ord_line_t VALUES
            (1, 1001, 101, 1, 250.0, 25.0),
            (2, 1001, 103, 2, 30.0, 3.0),
            (3, 1002, 101, 1, 250.0, 25.0),
            (4, 1003, 102, 2, 140.0, 14.0),
            (5, 1004, 104, 5, 75.0, 7.5),
            (6, 1005, 101, 10, 2500.0, 250.0),
            (7, 1006, 103, 3, 45.0, 4.5);

        -- Distractor stale backup table
        CREATE TABLE orders_bak AS
        SELECT * FROM ord_hdr_t WHERE ord_id <= 1002;
        """
    )
