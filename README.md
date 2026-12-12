# NSE Futures OI and PCR Dashboard

A local dashboard for NSE cash and F&O market data. The copied project runs on **http://127.0.0.1:8766** and is separate from the original project.

## Start

Double-click **Start Dashboard.cmd**. Keep the launcher window open while using the dashboard; close it to stop the service. It listens only on this computer at port 8766.

## Dashboard

- Shows all stored cash symbols and the listed-equity universe.
- Displays PCR (Put/Call OI), Futures OI and PCR (Put/Call Volume), along with retained price, delivery, coverage and live-change fields.
- Keeps NSE sector-index filters, date selection, metric thresholds, table sorting/filtering, CSV export and individual stock history.
- Keeps manually entered holdings and a separate private holdings backup.
- Downloads or imports NSE cash and F&O reports on demand.
- Prepares a market-only ZIP for Google Drive. Private holdings are excluded from that ZIP and use their own backup.

Metrics are calculated from stored NSE EOD files. Option PCR uses the nearest qualifying expiry and strikes within 10% of the cash close. Futures OI uses the nearest active expiry; change comparisons require matching expiries or contract baskets. Unavailable inputs remain blank. The dashboard does not place trades.

## Data and backups

The local database is data/research.db. Imported/downloaded raw reports are stored under data/downloads. The one-time dashboard migration removes obsolete signal, learning and supplemental research tables and related report archives. Cash and F&O history, the listed-equity master, contract sizes, report receipts and private holdings remain available.

The Drive market ZIP is regenerated from the current simplified schema when you choose Prepare market file for Drive. It contains market data only. Use Export private holdings backup separately for your watchlist and purchases.

## Optional hosted copy

The project retains its optional Render/Google Drive integration. Hosted updates are temporary until exported and saved to Drive. See README_RENDER.md for hosted configuration.
