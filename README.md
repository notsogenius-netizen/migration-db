# Invoice CSV to PostgreSQL Loader

This script loads invoice data from `data output 2.csv` into the PostgreSQL `cenomi.invoices` table with complex data transformations and foreign key lookups.

## Features

- **Robust Error Handling**: Single transaction with savepoints every 10,000 rows
- **Smart UPSERT**: When duplicate `pms_hmy` found, keeps record with most recent `pms_last_modified_date`
- **Foreign Key Lookups**: Automatically maps Customer_Code, Lease_Code, and Property_Code to their respective IDs
- **Progress Tracking**: Real-time progress bar showing rows processed
- **Comprehensive Logging**: Detailed logs to both file and console
- **Error Recovery**: Continues processing even if some rows fail, with detailed error logging
- **Date Parsing**: Handles various date formats (note: dates in source CSV appear corrupted)

## Installation

1. Install Python dependencies:
```bash
pip install -r requirements.txt
```

## Quick Start

### Test Your Connection First

Before loading data, test your database connection:

```bash
python3 test_connection.py
```

This script will:
- Read configuration from `.env` file
- Establish SSH tunnel if `USE_TUNNEL=true`
- Connect to the database
- Display PostgreSQL version and database info
- Check for required tables and row counts
- Verify the setup is ready for data loading

### Load Invoice Data

Run the script with your database connection URL:

```bash
python load_invoices.py --db-url "postgresql://username:password@host:port/database"
```

### Command Line Options

- `--db-url`: (Required) PostgreSQL connection URL
- `--files`: Which file(s) to load: `file1`, `file2`, or `both` (default: `both`)
  - `file1`: Load only "data output 2.csv" (~896k rows)
  - `file2`: Load only "XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv" (~19k rows)
  - `both`: Load both files in sequence
- `--csv-files`: Custom CSV file path(s) - overrides `--files` option
- `--batch-size`: Number of rows per savepoint (default: 10000)
- `--truncate`: ⚠️ TRUNCATE table before loading (deletes all existing data)
- `--tunnel`: Use SSH tunnel to connect to VPC-hosted database (requires environment variables)

### Examples

**Load both default files:**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi"
```

**Load only file1 (data output 2.csv):**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi" \
  --files file1
```

**Load only file2 (XX_CC_TP_CustomerInvoice_V1):**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi" \
  --files file2
```

**Load custom file(s):**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi" \
  --csv-files "my_custom_file.csv"
```

**Load multiple custom files:**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi" \
  --csv-files "file1.csv" "file2.csv" "file3.csv" \
  --batch-size 10000
```

**TRUNCATE table before loading (fresh start):**
```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypassword@localhost:6003/cenomi" \
  --truncate
```
⚠️ **WARNING**: `--truncate` deletes ALL existing data in the invoices table!

**Connect via SSH tunnel to VPC-hosted database:**
```bash
# Set environment variables for SSH tunnel
export SSH_HOST="bastion.example.com"
export SSH_USER="ec2-user"
export SSH_KEY_FILE="/path/to/key.pem"
export DB_HOST="db.vpc.internal"
export SSH_PORT="22"  # optional, defaults to 22
export DB_PORT="5432"  # optional, defaults to 5432

# Run with tunnel flag
python load_invoices.py \
  --db-url "postgresql://dbuser:dbpassword@db.vpc.internal:5432/cenomi" \
  --tunnel
```

### SSH Tunnel Configuration

When your database is hosted in a VPC and requires SSH bastion access, use the `--tunnel` flag along with these environment variables:

**Required Environment Variables:**
- `SSH_HOST`: Bastion server hostname or IP address
- `SSH_USER`: SSH username for bastion server
- `SSH_KEY_FILE`: Path to SSH private key file (.pem)
- `DB_HOST`: Database hostname within the VPC

**Optional Environment Variables:**
- `SSH_PORT`: SSH port (default: 22)
- `DB_PORT`: Database port (default: 5432)

**Example .env file:**
```bash
# Database connection
DATABASE_URL=postgresql://dbuser:dbpassword@db.vpc.internal:5432/cenomi

# SSH Tunnel configuration
SSH_HOST=bastion.example.com
SSH_USER=ec2-user
SSH_KEY_FILE=/Users/username/.ssh/bastion-key.pem
DB_HOST=db.vpc.internal
SSH_PORT=22
DB_PORT=5432
```

**Using the run_loader.sh script with tunnel:**
```bash
# Set USE_TUNNEL=true in your .env file or export it
export USE_TUNNEL=true

# Run the script
./run_loader.sh
```

## Data Transformations

### Duplicate Handling (UPSERT)

The script uses `pms_hmy` as a unique identifier. When loading data:
- If `pms_hmy` doesn't exist → INSERT new record
- If `pms_hmy` exists → Compare `pms_last_modified_date`:
  - If CSV record is **newer** → UPDATE existing record with CSV data
  - If DB record is **newer or equal** → SKIP, keep existing record
  - If both dates are NULL → SKIP

This ensures you always have the most up-to-date invoice data.

### Foreign Key Mappings

The script performs the following lookups:

1. **tenant_profile_id**: CSV `Customer_Code` → `tenant_profiles.customer_code`
2. **lease_id**: CSV `Lease_Code` → `leases.pms_tenant_code`
3. **property_id**: CSV `Property_Code` → `properties.pms_property_code`
4. **brand_id**: CSV `Lease_Code` → `leases.brand_id`

### Field Mappings

| CSV Column | Database Column | Type | Notes |
|------------|----------------|------|-------|
| HMY | pms_hmy | int8 | Unique identifier from source system |
| Charge_Code | charge_code | text | Direct mapping |
| Charge_Name | charge_name | text | Direct mapping |
| Currency | currency | text | Direct mapping |
| Net_Amount | net_amount | numeric(20,2) | Decimal conversion |
| Vat_Amount | vat_amount | numeric(20,2) | Decimal conversion |
| Gross_Amount | gross_amount | numeric(20,2) | Decimal conversion |
| Paid_amount | paid_amount | numeric(20,2) | Decimal conversion |
| Balance | balance | numeric(20,2) | Decimal conversion |
| Payment_Status | payment_status | text | Direct mapping |
| Doc_Seq | doc_seq | text | Direct mapping |
| Invoice_Date | invoice_date | timestamp | Date parsing (may be NULL) |
| Due_Date | due_date | timestamp | Date parsing (may be NULL) |
| Postdate | post_date | timestamp | Date parsing (may be NULL) |
| CreatedDate | pms_created_date | timestamp | Date parsing (may be NULL) |
| LastModifiedDate | pms_last_modified_date | timestamp | Date parsing (may be NULL) |

### Generated Fields

- `invoice_id`: UUID automatically generated
- `created_at`, `updated_at`: Current timestamp
- `created_by`, `updated_by`: NULL
- `payment_date`, `transaction_date`: NULL

## Output Files

1. **invoice_loader.log**: Complete execution log with timestamps
2. **invoice_loader_errors.log**: CSV file listing all failed rows with error details

## Performance

- Processes ~900,000 rows
- Uses savepoints every 10,000 rows for transaction safety
- Preloads all lookup tables into memory for fast processing
- Estimated time: 15-30 minutes depending on database performance

## Important Notes

### Date Format Issue

The source CSV contains dates in an unusual format (e.g., "01:31.4", "44:10.9") that cannot be parsed as valid timestamps. The script will:
- Attempt to parse dates in various common formats
- Set dates to NULL if parsing fails
- Log all parsing failures to the debug log

**You may need to manually update date fields after the initial load.**

### Missing Foreign Keys

If the script cannot find matching records in the lookup tables (tenant_profile, leases, properties), it will:
- Set the foreign key to NULL
- Continue processing the row
- Log the missing lookup in the debug log

Check the logs for any missing mappings that need to be resolved.

## Troubleshooting

### Connection Issues

If you get connection errors:
- Verify the database URL format is correct
- Check that the database server is accessible
- Ensure your credentials are valid
- Verify the database name exists

### Schema Issues

If you get "relation does not exist" errors:
- Verify the schema name is `cenomi`
- Check that the `invoices` table exists
- Ensure all lookup tables (tenant_profile, leases, properties) exist
- Verify you have INSERT permissions on the invoices table

### Memory Issues

If the script runs out of memory:
- Reduce the `--batch-size` parameter
- Ensure your system has sufficient RAM (recommend 4GB+)

### Transaction Timeout

If you experience transaction timeouts:
- Reduce the `--batch-size` parameter to commit more frequently
- Check PostgreSQL timeout settings
- Ensure the database isn't under heavy load

## Success Criteria

At the end of execution, the script will display:
- Total rows processed
- Successful inserts
- Failed rows (with details in error log)
- Skipped rows

A successful run should have:
- Successful inserts close to total rows
- Minimal failed/skipped rows
- Clean error log (or only expected failures)

