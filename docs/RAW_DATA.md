# Reconstruct the public-data pipeline

## Verify this release

The project was evaluated using team-generated ERP records and independently sourced public logistics data. The [input manifest](public_input_manifest.json) identifies all 15 public files consumed by the file-based pipeline, their publisher, source URL, retained fields, byte length and SHA-256. A checksum identifies the exact file version. The original download time was unrecorded. The separate local file modification timestamp helps identify the retained copy.

Extract public files under the paths in the manifest, relative to `data/raw`. Use `DATA_RAW_DIR` to point to another root. From the project root run:

```powershell
python scripts/download_raw_data.py --verify
```

The verifier reports missing or changed files and returns a nonzero exit status on a mismatch. Use `--source olist` to verify just that publisher. The release ZIP contains the jury case, its small public excerpt and the measured seller report. The raw downloads stay separate.

After verification, run `python scripts/extract_case_public_signal.py` to regenerate the Suez excerpt and `python scripts/evaluate_public_sellers.py --output docs/public_seller_validation.json` to regenerate the seller study. The first command checks the PortWatch fingerprint before extracting the row. Both run offline with the registered source files.

| Question | Inputs and reproducible result |
| --- | --- |
| Which historical records were observed? | Olist order placement, seller assignment, promised delivery and actual customer delivery support the [forward seller evaluation](PUBLIC_SELLER_VALIDATION.md). DataCo observed shipping durations inform generator calibration. PortWatch vessel counts supply maritime context. The economic and weather snapshots retain their source units and dates. |
| Which quantities did the team construct? | Supplier and component master records, purchase-order lines, warehouse stock, safety stock, usage, costs, shipment plans and potential backup supply in the operational example are synthetic. The industry case fixes its inputs directly in the [case builder](../scripts/restore_industry_case.py), so it needs no random seed. |
| How do I reproduce the operational example? | Restore the compact demo and run `python scripts/restore_industry_case.py` in its database. Follow the [case record](INDUSTRY_CASE.md) from score to warning to scenario. One public passage count is reproduced from the pinned PortWatch file and is available in the ZIP. |
| How do I reproduce the full synthetic history? | The generator defaults are seed 42, 60 suppliers, 250 components, 8 warehouses, 18 months and an end date of 31 October 2026. The independent order-warning study uses seed 9137 and its own cohort. The generator settings are recorded alongside the file fingerprints. Live APIs can change across runs. [Order study](ORDER_WARNINGS.md) |

The clean ZIP contains model artifacts, the synthetic jury snapshot and archived benchmarks. Restore the snapshot for the presentation. To retrain or rebuild the full pipeline, create a separate database, install the dependencies, and place approved source files in the folders below. Follow the source terms and record download dates and file checksums. The public sources can change between releases.

### 1. Olist Brazilian E-Commerce Dataset
- **Directory**: `data/raw/Olist Brazilian E-Commerce Dataset/`
- **Source**: [Kaggle: Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)
- **Key Files**: `olist_orders_dataset.csv`, `olist_order_items_dataset.csv`, `olist_sellers_dataset.csv`, `olist_customers_dataset.csv`, `olist_products_dataset.csv`, `olist_geolocation_dataset.csv`
- **Purpose**: Real-world e-commerce delivery delays, transit duration, and empirical seller performance tracking.

### 2. DataCo Global Supply Chain Dataset
- **Directory**: `data/raw/DataCo Smart Supply Chain/`
- **Source**: [Kaggle: DataCo Smart Supply Chain for Big Data Analysis](https://www.kaggle.com/datasets/shashwatwork/dataco-smart-supply-chain-for-big-data-analysis)
- **Key File**: `DataCoSupplyChainDataset.csv`
- **Purpose**: Global multi-tier shipment scheduled transit vs actual late delivery benchmarks.

### 3. IMF PortWatch Maritime Chokepoint & Daily Port Calls
- **Directory**: `data/raw/IMF_PortWatch/`
- **Source**: [IMF PortWatch Open Data Platform](https://portwatch.imf.org/)
- **Key Files**: Daily AIS port calls and chokepoint transit vessel counts for Suez, Panama, Bab el-Mandeb, Malacca, and Strait of Hormuz.
- **Purpose**: Real-time maritime disruption tracking and historical real-event backtests (Red Sea 2023–24, Covid 2020–21).

### 4. World Bank Logistics Performance Index (LPI)
- **Directory**: `data/raw/World Bank Logistics Performance Index/`
- **Source**: [World Bank DataBank: Logistics Performance Index](https://lpi.worldbank.org/)
- **Key File**: `LPICSV.csv`
- **Purpose**: Country-level customs efficiency, infrastructure quality, and logistics competence.

### 5. Federal Reserve Bank of New York: GSCPI
- **Directory**: `data/raw/New York Fed – Global Supply Chain Pressure Index/`
- **Source**: [FRBNY Global Supply Chain Pressure Index](https://www.newyorkfed.org/research/policy/gscpi)
- **Key File**: `gscpi_data.xls`
- **Purpose**: Macroeconomic supply chain pressure index and cross-border shipping sentiment.

### 6. Open-Meteo Historical & Forecast Weather Archive
- **Directory**: `data/raw/WEATHER/`
- **Source**: [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)
- **Pinned files**: Four archived CSVs contain hourly measurements for 24 grid locations. Their metadata blocks list 7, 8, 8 and 1 location respectively. The manifest gives the filenames and weather fields used.


## Rebuild

Run `python scripts/download_raw_data.py` for the source locations and `python scripts/download_raw_data.py --verify` to validate the downloaded files. In a separate demo reconstruction database apply `python -m alembic upgrade head`, then `python -m supplypulse.pipeline run --all --as-of 2026-10-31` from the repository root. This pipeline generates synthetic operations and trains models. Review the source mode and dates for external services when comparing a new run with historical metrics.
