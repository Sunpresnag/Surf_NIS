PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS releases (
    release_id TEXT PRIMARY KEY, imported_at TEXT NOT NULL,
    first_date TEXT NOT NULL, last_date TEXT NOT NULL, assumptions_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS active_release (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    release_id TEXT NOT NULL REFERENCES releases
);
CREATE TABLE IF NOT EXISTS sources (
    release_id TEXT NOT NULL REFERENCES releases, source TEXT NOT NULL,
    path TEXT NOT NULL, sha256 TEXT NOT NULL, row_count INTEGER NOT NULL CHECK (row_count >= 0),
    PRIMARY KEY (release_id, source)
);
CREATE TABLE IF NOT EXISTS imports (
    import_id INTEGER PRIMARY KEY, attempted_at TEXT NOT NULL, release_id TEXT REFERENCES releases,
    source_path TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('imported','unchanged','reactivated','rejected')),
    message TEXT
);
CREATE TABLE IF NOT EXISTS products (
    release_id TEXT NOT NULL REFERENCES releases, sku_id TEXT NOT NULL,
    product_name TEXT NOT NULL, category TEXT NOT NULL, unit TEXT NOT NULL,
    shelf_life_days INTEGER NOT NULL CHECK (shelf_life_days IN (1,2)), source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, sku_id)
);
CREATE TABLE IF NOT EXISTS prices (
    release_id TEXT NOT NULL, sku_id TEXT NOT NULL,
    purchase_kopecks INTEGER NOT NULL, sale_kopecks INTEGER NOT NULL, disposal_kopecks INTEGER NOT NULL,
    PRIMARY KEY (release_id, sku_id), FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE TABLE IF NOT EXISTS days (
    release_id TEXT NOT NULL, date TEXT NOT NULL, sku_id TEXT NOT NULL, available_at TEXT NOT NULL,
    opening_stock_qty INTEGER NOT NULL, placed_qty INTEGER NOT NULL, received_qty INTEGER NOT NULL,
    sold_before_arrival_qty INTEGER NOT NULL, sold_after_arrival_qty INTEGER NOT NULL,
    sold_qty INTEGER NOT NULL, wasted_qty INTEGER NOT NULL, closing_stock_qty INTEGER NOT NULL,
    closing_in_transit_qty INTEGER NOT NULL, source_row INTEGER NOT NULL,
    CHECK (opening_stock_qty + received_qty - sold_qty - wasted_qty = closing_stock_qty),
    CHECK (sold_before_arrival_qty + sold_after_arrival_qty = sold_qty),
    PRIMARY KEY (release_id, date, sku_id), FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE INDEX IF NOT EXISTS days_sku ON days(release_id, sku_id, date);
CREATE TABLE IF NOT EXISTS orders (
    release_id TEXT NOT NULL, order_id TEXT NOT NULL, sku_id TEXT NOT NULL,
    ordered_at TEXT NOT NULL, scheduled_receipt_at TEXT NOT NULL, ordered_qty INTEGER NOT NULL,
    outside_observation_window INTEGER NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, order_id),
    UNIQUE (release_id, sku_id, ordered_at), FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE TABLE IF NOT EXISTS batches (
    release_id TEXT NOT NULL, batch_id TEXT NOT NULL, order_id TEXT NOT NULL, sku_id TEXT NOT NULL,
    received_at TEXT NOT NULL, expires_at TEXT NOT NULL, received_qty INTEGER NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, batch_id),
    UNIQUE (release_id, order_id),
    FOREIGN KEY (release_id, order_id) REFERENCES orders, FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE TABLE IF NOT EXISTS receipts (
    release_id TEXT NOT NULL, receipt_id TEXT NOT NULL, order_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    sku_id TEXT NOT NULL, received_at TEXT NOT NULL, received_qty INTEGER NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, receipt_id),
    UNIQUE (release_id, order_id),
    FOREIGN KEY (release_id, order_id) REFERENCES orders, FOREIGN KEY (release_id, batch_id) REFERENCES batches,
    FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE TABLE IF NOT EXISTS stock_at_close (
    release_id TEXT NOT NULL, date TEXT NOT NULL, sku_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    usable_qty INTEGER NOT NULL CHECK (usable_qty > 0),
    PRIMARY KEY (release_id, date, sku_id, batch_id),
    FOREIGN KEY (release_id, date, sku_id) REFERENCES days, FOREIGN KEY (release_id, batch_id) REFERENCES batches
);
CREATE TABLE IF NOT EXISTS calendar (
    release_id TEXT NOT NULL REFERENCES releases, date TEXT NOT NULL,
    is_weekend INTEGER NOT NULL, is_public_holiday INTEGER NOT NULL, is_day_off INTEGER NOT NULL,
    is_working_saturday INTEGER NOT NULL, is_long_weekend INTEGER NOT NULL,
    is_school_holiday INTEGER, school_holiday_status TEXT NOT NULL, holiday_name TEXT NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, date)
);
CREATE TABLE IF NOT EXISTS events (
    release_id TEXT NOT NULL REFERENCES releases, event_id TEXT NOT NULL,
    event_name TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL, announced_date TEXT,
    distance_m INTEGER, major_event_flag INTEGER NOT NULL, road_closure_flag INTEGER NOT NULL,
    metro_exit_restriction_flag INTEGER NOT NULL, included_in_model INTEGER NOT NULL,
    source_id TEXT NOT NULL, source_url TEXT NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, event_id)
);
CREATE TABLE IF NOT EXISTS weather_forecasts (
    release_id TEXT NOT NULL REFERENCES releases, target_date TEXT NOT NULL, published_at TEXT NOT NULL,
    temp_open_mean REAL NOT NULL, precip_open_mm REAL NOT NULL, wind_open_mean_ms REAL NOT NULL,
    source_row INTEGER NOT NULL, PRIMARY KEY (release_id, target_date, published_at)
);
CREATE TABLE IF NOT EXISTS features (
    release_id TEXT NOT NULL, as_of_date TEXT NOT NULL, as_of_at TEXT NOT NULL,
    target_date TEXT NOT NULL, sku_id TEXT NOT NULL, closing_stock_as_of_qty INTEGER NOT NULL,
    sold_as_of_qty INTEGER NOT NULL, sold_7_days_before_as_of_qty INTEGER, known_receipt_d1_qty INTEGER NOT NULL,
    target_weekday INTEGER NOT NULL, target_month INTEGER NOT NULL, target_is_day_off INTEGER NOT NULL,
    target_is_holiday INTEGER NOT NULL, target_long_weekend INTEGER NOT NULL, target_tourism_season_prior REAL NOT NULL,
    target_nearby_announced_events INTEGER NOT NULL, target_announced_road_closure INTEGER NOT NULL,
    target_announced_metro_restriction INTEGER NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, as_of_date, sku_id),
    FOREIGN KEY (release_id, sku_id) REFERENCES products,
    FOREIGN KEY (release_id, as_of_date, sku_id) REFERENCES days
);
CREATE TABLE IF NOT EXISTS evaluation_demand (
    release_id TEXT NOT NULL, date TEXT NOT NULL, sku_id TEXT NOT NULL, potential_demand_qty INTEGER NOT NULL,
    demand_before_arrival_qty INTEGER NOT NULL, demand_after_arrival_qty INTEGER NOT NULL,
    unmet_demand_qty INTEGER NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, date, sku_id), FOREIGN KEY (release_id, date, sku_id) REFERENCES days
);
CREATE TABLE IF NOT EXISTS evaluation_batches (
    release_id TEXT NOT NULL, batch_id TEXT NOT NULL, sold_day_0_qty INTEGER NOT NULL,
    sold_day_1_qty INTEGER NOT NULL, wasted_qty INTEGER NOT NULL, closing_stock_qty INTEGER NOT NULL,
    PRIMARY KEY (release_id, batch_id), FOREIGN KEY (release_id, batch_id) REFERENCES batches
);
CREATE TABLE IF NOT EXISTS evaluation_external (
    release_id TEXT NOT NULL, date TEXT NOT NULL, payload_json TEXT NOT NULL, source_row INTEGER NOT NULL,
    PRIMARY KEY (release_id, date), FOREIGN KEY (release_id, date) REFERENCES calendar
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, release_id TEXT NOT NULL REFERENCES releases,
    as_of_at TEXT NOT NULL, target_date TEXT NOT NULL, created_at TEXT NOT NULL,
    model_version TEXT NOT NULL, policy_version TEXT, parameters_json TEXT NOT NULL,
    artifacts_json TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL, result_sha256 TEXT NOT NULL,
    UNIQUE (run_id, release_id)
);
CREATE TABLE IF NOT EXISTS forecasts (
    run_id TEXT NOT NULL, release_id TEXT NOT NULL, sku_id TEXT NOT NULL,
    forecast_sales_qty REAL CHECK (forecast_sales_qty >= 0),
    PRIMARY KEY (run_id, sku_id), FOREIGN KEY (run_id, release_id) REFERENCES runs (run_id, release_id),
    FOREIGN KEY (release_id, sku_id) REFERENCES products
);
CREATE TABLE IF NOT EXISTS recommendations (
    run_id TEXT NOT NULL, sku_id TEXT NOT NULL, recommended_order_qty INTEGER CHECK (recommended_order_qty >= 0),
    receipt_if_ordered_at TEXT, status TEXT NOT NULL, explanation TEXT,
    PRIMARY KEY (run_id, sku_id), FOREIGN KEY (run_id, sku_id) REFERENCES forecasts
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, sku_id TEXT NOT NULL,
    decided_at TEXT NOT NULL, manager_order_qty INTEGER NOT NULL CHECK (manager_order_qty >= 0), reason TEXT,
    FOREIGN KEY (run_id, sku_id) REFERENCES recommendations
);
CREATE INDEX IF NOT EXISTS decisions_by_run ON decisions(run_id, sku_id, decided_at);
