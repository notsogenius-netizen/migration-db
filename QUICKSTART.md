# Quick Start Guide

## Prerequisites

- Python 3.7 or higher
- PostgreSQL database with `cenomi` schema
- Access to the database with INSERT permissions
- The following tables must exist and be populated:
  - `tenant_profile` (with `customer_code` column)
  - `leases` (with `pms_tenant_code`, `lease_id`, `brand_id` columns)
  - `properties` (with `pms_property_code`, `property_id` columns)
  - `cenomi.invoices` (target table for data load)

## Installation

1. **Install Python dependencies:**

```bash
pip install -r requirements.txt
```

## Running the Loader

### Option 1: Load Both Files (Default)

```bash
python load_invoices.py --db-url "postgresql://username:password@host:port/database"
```

This will automatically load both CSV files in sequence:
1. `data output 2.csv` (~896k rows)
2. `XX_CC_TP_CustomerInvoice_V1 - Sheet1.csv` (~19k rows)

**Example:**

```bash
python load_invoices.py --db-url "postgresql://admin:mypass123@localhost:6003/cenomi"
```

### Option 2: Load Only File 1

If you only want to load the main data file:

```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypass123@localhost:6003/cenomi" \
  --files file1
```

### Option 3: Load Only File 2

If you only want to load the supplementary data file:

```bash
python load_invoices.py \
  --db-url "postgresql://admin:mypass123@localhost:6003/cenomi" \
  --files file2
```

### Option 4: Load Custom Files

```bash
python load_invoices.py \
  --db-url "postgresql://username:password@host:port/database" \
  --csv-files "my_custom_file.csv"
```

Or multiple custom files:

```bash
python load_invoices.py \
  --db-url "postgresql://username:password@host:port/database" \
  --csv-files "file1.csv" "file2.csv" "file3.csv"
```

### Option 2: Using Environment Variable

```bash
export DATABASE_URL="postgresql://username:password@host:port/database"
python load_invoices.py --db-url "$DATABASE_URL"
```

### Option 3: Using the Shell Script

```bash
# Create .env file (one time only)
cat > .env << EOF
DATABASE_URL=postgresql://username:password@host:port/database
BATCH_SIZE=10000
CSV_FILE=data output 2.csv
EOF

# Run the loader
./run_loader.sh
```

## What to Expect

When you run the script, you'll see:

1. **Connection confirmation:**
   ```
   Connecting to database...
   Database connection established
   ```

2. **Lookup table loading:**
   ```
   Loading tenant profiles...
   Loaded 5,234 tenant profiles
   Loading leases...
   Loaded 8,456 leases
   Loading properties...
   Loaded 123 properties
   ```

3. **Progress bar:**
   ```
   Loading invoices: 45%|████████████         | 400000/896581 [05:23<06:42, 1234.56 rows/s]
   ```

4. **Final summary:**
   ```
   ================================================================================
   LOAD SUMMARY
   ================================================================================
   Total rows in CSV:      896,581
   Successful inserts:     895,234
   Failed rows:            147
   Skipped rows:           1,200
   ================================================================================
   ```

## Important: Duplicate Handling

The script now handles duplicate `pms_hmy` values intelligently:
- **First run**: All new records are inserted
- **Subsequent runs**: Compares `pms_last_modified_date` and keeps the most recent version
- **Safe to re-run**: You can load the same CSV multiple times without creating duplicates

This means you can safely run both files even if they contain overlapping `pms_hmy` values!

## Expected Runtime

- **Small datasets (<100k rows):** 2-5 minutes
- **Medium datasets (100k-500k rows):** 5-15 minutes
- **Large datasets (500k-1M rows):** 15-30 minutes
- **Your dataset (~900k rows):** ~20-25 minutes

## Monitoring Progress

The script creates two log files:

1. **invoice_loader.log** - Complete execution log
   ```bash
   tail -f invoice_loader.log
   ```

2. **invoice_loader_errors.log** - Failed rows (only if errors occur)
   ```bash
   cat invoice_loader_errors.log
   ```

## Common Issues

### Issue: "relation does not exist"

**Solution:** Check that the schema and table names are correct:
```sql
SELECT table_name 
FROM information_schema.tables 
WHERE table_schema = 'cenomi' AND table_name = 'invoices';
```

### Issue: "connection refused"

**Solution:** Check that PostgreSQL is running and accessible:
```bash
psql -h host -p port -U username -d database -c "SELECT 1"
```

### Issue: "permission denied"

**Solution:** Grant INSERT permission:
```sql
GRANT INSERT ON cenomi.invoices TO your_username;
```

### Issue: High number of failed rows

**Solution:** Check the error log for specific issues:
```bash
head -20 invoice_loader_errors.log
```

Common causes:
- Missing foreign key references (tenant, lease, or property not found)
- Data type mismatches
- Constraint violations

## Verifying the Load

After the load completes, verify the data:

```sql
-- Check total count
SELECT COUNT(*) FROM cenomi.invoices;

-- Check recent inserts
SELECT invoice_id, charge_name, gross_amount, created_at 
FROM cenomi.invoices 
ORDER BY created_at DESC 
LIMIT 10;

-- Check for NULL foreign keys (may need manual cleanup)
SELECT 
    COUNT(*) FILTER (WHERE tenant_profile_id IS NULL) as missing_tenant,
    COUNT(*) FILTER (WHERE lease_id IS NULL) as missing_lease,
    COUNT(*) FILTER (WHERE property_id IS NULL) as missing_property
FROM cenomi.invoices;

-- Check date parsing success rate
SELECT 
    COUNT(*) FILTER (WHERE invoice_date IS NOT NULL) as has_invoice_date,
    COUNT(*) FILTER (WHERE invoice_date IS NULL) as missing_invoice_date,
    COUNT(*) as total
FROM cenomi.invoices;
```

## Next Steps

1. **Review the error log** if any rows failed
2. **Check for missing foreign keys** and update lookup tables if needed
3. **Verify date fields** - the source CSV has date format issues
4. **Run data validation queries** to ensure data quality
5. **Update NULL dates** if you have the correct date information

## Need Help?

- Check `README.md` for detailed documentation
- Review `invoice_loader.log` for detailed execution logs
- Look at `example_usage.py` for programmatic usage examples

