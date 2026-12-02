# Neousys Warehouse Operations App

Flask web app for the NTA warehouse, backed by the existing PostgreSQL database
(`receiving_log`, `wo_details`, `outgoing_records`, `warehouse_borrow_log`, ...).

![Demo: serial search, scanning serials into a receiving invoice, and the borrow log](Animation.gif)

## Features

- **Serial / SO lookup** (sidebar search): finds receiving records by serial number
  (case-insensitive, ignores surrounding spaces, lists *all* matches) plus used
  history from `wo_details`. Order numbers open the work-order viewer.
- **Receiving** (`/receiving`): generate a receiving template from shipment files,
  enter serials by scanning or pasting, generate consecutive serial lists, and
  produce the incoming Word form. See [RECEIVING.md](RECEIVING.md).
- **Work orders** (`/work-orders/`), **Inventory count** (`/inventory-count`),
  **Warehouse borrow log** (`/warehouse-borrow-log/`). See [INVENTORY_LOOKUP.md](INVENTORY_LOOKUP.md).
- **JSON API**: `GET /api/lookup?serial_number=...` and the token-protected
  `POST /api/sheet-update` (see below).


| Setting | Purpose |
|---|---|
| `DATABASE_DSN` | PostgreSQL URL (URL-encode special characters in the password). Required. |
| `SECRET_KEY` | Stable random key so sessions survive restarts. |
| `MRP_BASE_URL`, `MES_BASE_URL` | Inventory and MES services. |
| `INVOICE_DIR`, `OUTGOING_DIR` | Shared document folders. Default to `~/OneDrive - neousys-tech/Share NTA Warehouse/...` for the user running the app. |
| `RECEIVING_REFERENCE_PATH`, `RECEIVING_INCOMING_TEMPLATE_PATH` | Receiving POD reference workbook and incoming Word template (same OneDrive default). |
| `SHEET_UPDATE_TOKEN` | Enables `POST /api/sheet-update`. Unset = endpoint disabled. |
| `RECEIVING_REQUIRED_SHARES` | Shares checked by `/health` and at startup (`;`-separated). Default `\\quickbook2024\d`. |


